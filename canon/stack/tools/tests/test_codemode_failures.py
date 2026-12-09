"""Code Mode failure semantics (bench 11-24, findings 1 and 2).

One rule: a call that does not succeed throws a FrostlineError; a call that returns has ok: true. A typed failure the script can
act on (not found, expectation unmet, busy, a refusal, a verb's own timeout) is catchable and the run goes on. A failure that
leaves the device unverified, or a budget or security stop, ends the run and says so.
The guest is node running the real prelude against a real Broker (see codemode_bridge.py).
"""

import json
import os
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import codemode_bridge as bridge  # noqa: E402
import frostline_run as RUN  # noqa: E402
from test_goru_containment import _worker  # noqa: E402

EXAMPLES = HERE.parent / "examples" / "run"


Reply = dict[str, Any] | Callable[[list[str]], dict[str, Any]]


def tree(*labels: str, **more: object) -> dict[str, Any]:
    nodes = [
        {
            "i": i,
            "p": -1,
            "cls": "UIButton",
            "label": label,
            "vis": True,
            "button": True,
            "c": [100, 40 + i * 30],
        }
        for i, label in enumerate(labels)
    ]
    return {
        "ok": True,
        "cmd": "ui-tree",
        "nodes": nodes,
        "truncated": False,
        "screen": [390, 844],
        **more,
    }


class Device:
    """a fake frostline client: replies by verb (argv[3]); records every verb it was asked for. A tap by label is told from a tap
    at a point as "tap-label" (the label follows a `--`)."""

    def __init__(self, **replies: Reply) -> None:
        self.replies: dict[str, Reply] = {"look": tree("Home", "Go"), **replies}
        self.verbs: list[str] = []

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        verb = argv[3]
        if verb == "tap" and "--" in argv[4:]:
            verb = "tap-label"
        self.verbs.append(verb)
        reply = self.replies.get(verb, {"ok": True, "cmd": verb})
        return dict(reply) if isinstance(reply, dict) else reply(argv)


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

MISS = {
    "ok": False,
    "cmd": "tap-label",
    "error": "not-found",
    "message": '"Definitely Not Here 123" is not visible',
}


def run(
    script: str,
    device: Device,
    max_calls: int = RUN.MAX_CALLS,
    token_policy: dict[str, Any] | None = None,
    capture_images: bool = False,
) -> tuple[int, str, "RUN.Broker"]:
    return bridge.run_guest(
        script,
        device,
        max_calls=max_calls,
        token_policy=token_policy,
        capture_images=capture_images,
    )


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class CatchableFailures(unittest.TestCase):
    def test_a_script_can_try_check_and_branch(self) -> None:
        """the bench repro: fl.snapshot(); try { await d.tap(missing) } catch {}; fl.snapshot() crashed with a TypeError"""
        device = Device(**{"tap-label": MISS})
        code, out, broker = run(
            'fl.snapshot(); let found = true; try { await d.tap("Definitely Not Here 123") } catch (e) { found = e.code }\n'
            "const after = fl.snapshot(); return {found, labels: after.visible_text().items}",
            device,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out), {"found": "not-found", "labels": ["Home", "Go"]}
        )
        self.assertIsNone(broker.first_failure)
        self.assertEqual(device.verbs.count("look"), 2)

    def test_a_typed_failure_is_an_error_with_its_reply_and_the_run_goes_on(
        self,
    ) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker = run(
            'const kinds = []; for (const label of ["a", "b"]) { try { d.tap(label) } catch (e) {\n'
            "kinds.push([e.name, e.code, e.call, e.reply.ok, e.message]) } }\n"
            "d.tap({x: 1, y: 2}); return kinds",
            device,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out),
            [["FrostlineError", "not-found", "tap", False, MISS["message"]]] * 2,
        )
        self.assertEqual(device.verbs, ["tap-label", "tap-label", "tap"])
        self.assertIsNone(broker.first_failure)

    def test_every_typed_failure_kind_the_script_can_act_on_is_catchable(self) -> None:
        for error in (
            "not-found",
            "expectation",
            "busy",
            "no-effect",
            "stale-ref",
            "permission",
            "timeout",
            "unsupported",
        ):
            with self.subTest(error=error):
                device = Device(
                    **{
                        "tap-label": {
                            "ok": False,
                            "cmd": "tap-label",
                            "error": error,
                            "message": "said " + error,
                        }
                    }
                )
                code, out, broker = run(
                    'try { d.tap("x") } catch (e) { var got = e.code }\n'
                    "d.tap({x: 1, y: 2}); return got",
                    device,
                )
                self.assertEqual((code, out.strip()), (0, error), out)
                self.assertIsNone(broker.first_failure)

    def test_a_namespace_failure_throws_like_a_core_failure(self) -> None:
        """frame.freeze said ok:false and went on while a missed tap ended the run (bench finding 2)"""
        device = Device(
            **{
                "frame": {
                    "ok": False,
                    "cmd": "frame",
                    "error": "unsupported",
                    "message": "frame freeze is unsupported here",
                }
            }
        )
        code, out, broker = run(
            "try { d.frame.freeze() } catch (e) { var got = [e.name, e.code, e.call, e.reply.ok] }\n"
            "return {got, again: d.status().ok}",
            device,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out),
            {
                "got": ["FrostlineError", "unsupported", "frame.freeze", False],
                "again": True,
            },
        )
        self.assertIsNone(broker.first_failure)

    def test_a_returned_reply_always_has_ok_true(self) -> None:
        device = Device(
            device={"ok": True, "cmd": "device list", "devices": [{"device": "d1"}]}
        )
        code, out, _ = run(
            "return [d.look().ok, d.frame.status().ok, d.device.list().ok, fl.snapshot().complete]",
            device,
        )
        self.assertEqual((code, json.loads(out)), (0, [True, True, True, True]), out)

    def test_removed_fl_helpers_throw_a_usage_error(self) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker = run(
            'try { fl.tap_and_diff("x") } catch (e) { var tapped = [e.name, e.code] }\n'
            'try { fl.wait_until(s => s.find({text: "Never"}).length > 0, 0) } catch (e) { var waited = e.message.slice(0, 20) }\n'
            "return {tapped, waited}",
            device,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out),
            {
                "tapped": [
                    "TypeError",
                    "usage",
                ],  # removed fl names throw a TypeError that names the successor
                "waited": "fl.wait_until is now",
            },
        )
        self.assertIsNone(broker.first_failure)

    def test_bad_arguments_are_catchable_and_print_the_accepted_shape(self) -> None:
        device = Device()
        code, out, broker = run(
            'try { d.tap("x", {count: "many"}) } catch (e) { var got = [e.name, e.code, e.message.includes("Accepted: d.tap")] }\n'
            "d.look(); return got",
            device,
        )
        self.assertEqual(
            (code, json.loads(out)), (0, ["TypeError", "usage", True]), out
        )
        self.assertIsNone(broker.first_failure)
        self.assertEqual(device.verbs, ["look"])


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class RunEndingFailures(unittest.TestCase):
    ENDING = {
        "timeout, reply lost": {
            "ok": False,
            "error": "timeout",
            "message": "inner call reached its wait limit",
        },
        "client could not start": {
            "ok": False,
            "error": "cli",
            "message": "inner call could not start: x",
        },
        "reply over budget": {
            "ok": False,
            "error": "budget",
            "message": "inner call reply exceeds 4 bytes",
        },
        "no JSON": {"ok": False, "error": "protocol-error", "message": "bad frame"},
        "tool bug": {
            "ok": False,
            "cmd": "tap-label",
            "error": "internal",
            "message": "boom",
        },
        "tool failed": {
            "ok": False,
            "cmd": "tap-label",
            "error": "tool-failed",
            "message": "boom",
        },
        "device failed": {
            "ok": False,
            "cmd": "tap-label",
            "error": "device-failed",
            "message": "boom",
        },
        "cleanup failed": {
            "ok": False,
            "cmd": "tap-label",
            "error": "cleanup-failed",
            "message": "boom",
        },
    }

    def test_a_failure_that_leaves_the_device_unverified_ends_the_run_and_says_so(
        self,
    ) -> None:
        for name, reply in self.ENDING.items():
            with self.subTest(name):
                device = Device(**{"tap-label": reply})
                code, out, broker = run(
                    'try { d.tap("x") } catch (e) {}\n'
                    "try { d.look() } catch (e) { var next = [e.code, e.reply.cause, e.message] }\n"
                    "try { fl.snapshot() } catch (e) { var snap = [e.name, e.code] }\n"
                    "return {next, snap}",
                    device,
                )
                self.assertEqual(code, 0, out)
                got = json.loads(out)
                self.assertEqual(got["next"][:2], ["run-stopped", reply["error"]])
                self.assertIn("tap", got["next"][2])
                self.assertIn("no later call runs", got["next"][2])
                self.assertEqual(
                    got["snap"], ["FrostlineError", "run-stopped"]
                )  # never a TypeError
                self.assertIsNotNone(broker.first_failure)
                self.assertEqual(
                    device.verbs, ["tap-label", "look"]
                )  # the failure's own screen lookup; nothing after the stop

    def test_a_teardown_that_left_resources_ends_the_run(self) -> None:
        partial = {
            "ok": False,
            "cmd": "down",
            "error": "cleanup-failed",
            "teardown": "partial",
            "remaining_resources": [{"kind": "supervisor"}],
        }
        device = Device(down=partial)
        code, out, broker = run(
            "try { d.down() } catch (e) { var got = [e.teardown, e.remaining_resources.length] }\n"
            "try { d.status() } catch (e) { var next = e.code }\nreturn {got, next}",
            device,
        )
        self.assertEqual(
            (code, json.loads(out)),
            (0, {"got": ["partial", 1], "next": "run-stopped"}),
            out,
        )

    def test_the_call_limit_and_a_malformed_call_still_end_the_run(self) -> None:
        device = Device()
        code, out, broker = run(
            "let n = 0; try { for (;;) { d.look(); n++ } } catch (e) { var stop = e.code } return {stop, n: n > 0}",
            device,
            max_calls=5,
        )
        self.assertEqual(json.loads(out), {"stop": "call-limit", "n": True}, out)
        code, out, broker = run(
            'try { call("exec", {argv: ["id"]}) } catch (e) {}\nreturn call("device", {path: "look", options: {}})',
            Device(),
        )
        self.assertEqual(json.loads(out)["error"], "run-stopped", out)


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class MalformedAndLimitedCalls(unittest.TestCase):
    """a frame the prelude never sends, and the call limit, end the run (review of #1486)"""

    def test_a_malformed_call_ends_the_run_whatever_op_it_names(self) -> None:
        for name, frame in (
            ("unknown device path", 'call("device", {path: "exec", options: {}})'),
            (
                "device path that is not a string",
                'call("device", {path: 7, options: {}})',
            ),
            ("record through device", 'call("device", {path: "record", options: {}})'),
            ("device frame without options", 'call("device", {path: "look"})'),
            ("record action", 'call("record", {action: "bogus"})'),
            ("artifacts action", 'call("artifacts", {action: "bogus"})'),
        ):
            with self.subTest(name):
                device = Device()
                code, out, broker = run(
                    f"try {{ {frame} }} catch (e) {{}}\n"
                    'try { d.look() } catch (e) { return e.code }\nreturn "went on"',
                    device,
                )
                self.assertEqual((code, out.strip()), (0, "run-stopped"), out)
                self.assertIsNotNone(broker.first_failure)
                self.assertEqual(
                    device.verbs, []
                )  # nothing after the malformed call reached the device

    def test_a_frame_with_extra_keys_ends_the_run(self) -> None:
        broker = RUN.Broker(Device(), run_id="r-env", device="d1", journal=False)
        self.assertEqual(
            broker.handle(
                {"op": "device", "args": {"path": "look", "options": {}}, "x": 1}
            )["error"],
            "usage",
        )
        self.assertEqual(
            broker.handle({"op": "device", "args": {"path": "look", "options": {}}})[
                "error"
            ],
            "run-stopped",
        )

    def test_a_script_mistake_in_a_valid_frame_stays_catchable(self) -> None:
        code, out, broker = run(
            'try { d.record({target: "Card", during: () => {}, bogus: 1}) } catch (e) { var got = e.name }\n'
            "try { fl.artifacts.list({cursor: 7}) } catch (e) { var listed = e.name }\n"
            "d.look(); return {got, listed}",
            Device(),
            capture_images=True,
        )
        self.assertEqual(code, 0, out)
        self.assertIsNone(broker.first_failure)

    def test_the_call_limit_stops_the_run_and_arms_the_hangup(self) -> None:
        code, out, broker = run(
            "const errors = [];\n"
            "for (let i = 0; i < 65; i++) { try { d.look() } catch (e) { errors.push(e.code) } }\n"
            "return errors",
            Device(),
            max_calls=5,
        )
        self.assertEqual(code, 0, out)
        errors = json.loads(out)
        self.assertEqual(errors[0], "call-limit")
        self.assertEqual(set(errors[1:]), {"run-stopped"})
        self.assertTrue(broker.limit_hit)
        self.assertTrue(broker.hangup)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["error"], "call-limit")

    def test_the_deadline_ends_the_run_and_the_next_call_says_run_stopped(self) -> None:
        broker = RUN.Broker(
            Device(),
            run_id="r-late",
            device="d1",
            journal=False,
            deadline=time.monotonic() - 1,
        )
        code, out, _ = bridge.run_guest(
            "const codes = [];\nfor (let i = 0; i < 2; i++) { try { d.look() } catch (e) { codes.push(e.code) } }\nreturn codes",
            Device(),
            broker=broker,
        )
        self.assertEqual((code, json.loads(out)), (0, ["timeout", "run-stopped"]), out)


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class BrokerFailedItsOwnChecks(unittest.TestCase):
    """a failure the broker itself produces (a lost, malformed or oversized reply) is never the script's to catch"""

    def ends(self, call: str, **replies: Reply) -> tuple[str, "RUN.Broker"]:
        code, out, broker = run(
            f"try {{ {call} }} catch (e) {{ var first = e.code }}\n"
            'try { d.logs() } catch (e) { return [first, e.code] }\nreturn [first, "went on"]',
            Device(**replies),
        )
        self.assertEqual(code, 0, out)
        return out, broker

    def test_a_reply_that_is_not_an_object_ends_the_run(self) -> None:
        out, broker = self.ends(
            "d.frame.freeze()", frame=lambda argv: cast(dict[str, Any], None)
        )
        self.assertEqual(json.loads(out), ["protocol-error", "run-stopped"])
        self.assertIsNotNone(broker.first_failure)

    def test_an_oversized_reply_ends_the_run(self) -> None:
        with mock.patch.object(RUN, "MAX_CALL_REPLY_BYTES", 400):
            out, _ = self.ends(
                "d.frame.freeze()",
                frame={"ok": True, "cmd": "frame", "pad": "x" * 1000},
            )
        self.assertEqual(json.loads(out), ["budget", "run-stopped"])

    def test_a_reply_the_broker_rejects_after_the_verb_answered_ends_the_run(
        self,
    ) -> None:
        for call, replies in (
            (
                "d.autopsy()",
                {"autopsy": {"ok": True, "cmd": "autopsy", "redacted": False}},
            ),
            (
                "d.logs()",
                {
                    "logs": {
                        "ok": True,
                        "cmd": "logs",
                        "cursor": "bad",
                        "lines": [],
                        "truncated": False,
                    }
                },
            ),
            (
                "d.device.list()",
                {"devices": {"ok": True, "cmd": "devices", "devices": "not a list"}},
            ),
        ):
            with self.subTest(call=call):
                out, broker = self.ends(call, **replies)
                self.assertEqual(json.loads(out)[1], "run-stopped", out)
                self.assertIsNotNone(broker.first_failure)

    def test_a_take_whose_device_broke_or_whose_reply_was_lost_ends_the_run(
        self,
    ) -> None:
        for name, reply in (
            (
                "device failed",
                {
                    "ok": False,
                    "cmd": "record",
                    "error": "device-failed",
                    "message": "gone",
                },
            ),
            (
                "lost",
                {
                    "ok": False,
                    "error": "timeout",
                    "message": "inner call reached its wait limit",
                },
            ),
        ):
            with self.subTest(name):
                code, out, broker = run(
                    'try { d.record({target: "Card", during: () => {}}) } catch (e) { var first = e.code }\n'
                    'try { d.look() } catch (e) { return [first, e.code] }\nreturn [first, "went on"]',
                    Device(record=reply),
                    capture_images=True,
                )
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out), ["capture-start", "run-stopped"], out)
                self.assertIsNotNone(broker.first_failure)

    def test_a_take_that_got_no_reply_at_all_ends_the_run(self) -> None:
        code, out, broker = run(
            'try { d.record({target: "Card", during: () => {}}) } catch (e) { var first = e.code }\n'
            'try { d.look() } catch (e) { return [first, e.code] }\nreturn [first, "went on"]',
            Device(record=lambda argv: cast(dict[str, Any], None)),
            capture_images=True,
        )
        self.assertEqual(
            (code, json.loads(out)), (0, ["capture-start", "run-stopped"]), out
        )

    def test_a_take_the_verb_refused_is_catchable_and_an_uncaught_one_is_the_runs(
        self,
    ) -> None:
        refused = {
            "ok": False,
            "cmd": "record",
            "error": "not-found",
            "message": "Card is not visible",
        }
        code, out, broker = run(
            'try { d.record({target: "Card", during: () => {}}) } catch (e) {}\nreturn d.look().ok',
            Device(record=refused),
            capture_images=True,
        )
        self.assertEqual((code, out.strip()), (0, "true"), out)
        self.assertIsNone(broker.first_failure)
        code, out, broker = run(
            'd.record({target: "Card", during: () => {}})',
            Device(record=refused),
            capture_images=True,
        )
        self.assertNotEqual(code, 0)
        self.assertTrue(broker.adopt_uncaught(), out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["call"]["verb"], "record")

    def test_the_image_budget_is_still_catchable(self) -> None:
        code, out, broker = run(
            "const got = []; for (let i = 0; i < 4; i++) { try { d.look({image: true}); got.push('ok') } catch (e) { got.push(e.code) } }\nreturn got",
            Device(look={"ok": True, "cmd": "look", "rows": [], "png_b64": PNG}),
            capture_images=True,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)[3], "image-budget")
        self.assertIsNone(broker.first_failure)


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class UncaughtFailures(unittest.TestCase):
    """a script that dies of a failure it did not catch fails the run with that call's typed error and evidence"""

    def finish(
        self, script: str, device: Device
    ) -> tuple[int, str, "RUN.Broker", bool]:
        code, out, broker = run(script, device)
        return code, out, broker, broker.adopt_uncaught()

    def test_the_run_fails_with_the_call_that_killed_it(self) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker, adopted = self.finish(
            'await d.tap("Definitely Not Here 123")', device
        )
        self.assertNotEqual(code, 0)
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["error"], "not-found")
        self.assertEqual(broker.first_failure["call"]["verb"], "tap")
        self.assertEqual(
            [row["label"] for row in broker.first_failure["rows"]]
            if broker.first_failure.get("rows")
            else [],
            [],
        )

    def test_an_expectation_keeps_its_unmet_condition_and_screen(self) -> None:
        screen = {"labels": ["Home", "Go"], "diff": None}
        device = Device(
            expect={
                "ok": False,
                "cmd": "expect",
                "error": "expectation",
                "first_unmet": "visible 'Done'",
                "screen": screen,
            }
        )
        code, out, broker, adopted = self.finish('d.expect({visible: "Done"})', device)
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["first_unmet"], "visible 'Done'")
        self.assertEqual(broker.first_failure["screen"], screen)

    def test_a_failure_the_script_caught_is_not_the_runs(self) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker, adopted = self.finish(
            'try { d.tap("x") } catch (e) {}\nthrow new Error("my own bug")', device
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(adopted)
        self.assertIsNone(broker.first_failure)

    def test_the_screen_rows_are_fetched_once_for_the_failure_that_ended_the_script(
        self,
    ) -> None:
        device = Device(
            **{"tap-label": MISS},
            look={"ok": True, "cmd": "look", "rows": [{"label": "Home"}]},
        )
        code, out, broker, adopted = self.finish(
            'for (const l of ["a", "b", "c"]) { try { d.tap(l) } catch (e) {} }\nd.tap("d")',
            device,
        )
        self.assertTrue(adopted, out)
        self.assertEqual(
            device.verbs.count("look"), 1
        )  # caught misses cost no diagnostic lookup
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["rows"], [{"label": "Home"}])

    def test_an_error_of_the_scripts_own_is_not_the_failure_it_caught_earlier(
        self,
    ) -> None:
        """the message of a caught miss appeared inside the script's own error text, and the run adopted the miss"""
        miss = {
            "ok": False,
            "cmd": "tap-label",
            "error": "not-found",
            "message": "missing",
        }
        device = Device(**{"tap-label": miss})
        code, out, broker, adopted = self.finish(
            'try { d.tap("x") } catch (e) {}\nd.look(); throw new Error("config key missing")',
            device,
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(adopted, out)
        self.assertIsNone(broker.first_failure)

    def test_a_message_with_several_lines_or_spaces_is_still_the_failure_that_killed_the_script(
        self,
    ) -> None:
        message = "line one\nline  two"
        device = Device(**{"tap-label": {**MISS, "message": message}})
        code, out, broker, adopted = self.finish('d.tap("x")', device)
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["message"], message)

    def test_the_error_keeps_the_verbs_message_as_it_was_written(self) -> None:
        message = "line one\nline  two"
        code, out, _ = run(
            'try { d.tap("x") } catch (e) { return e.message }',
            Device(**{"tap-label": {**MISS, "message": message}}),
        )
        self.assertEqual(
            (code, json.loads(out) if out.startswith('"') else out.strip()),
            (0, message),
            out,
        )

    def test_a_script_that_rethrows_an_earlier_error_dies_of_that_call(self) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker, adopted = self.finish(
            'let first; try { d.tap("a") } catch (e) { first = e }\ntry { d.tap("b") } catch (e) {}\nthrow first',
            device,
        )
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["id"], 1)

    def test_a_stack_the_script_printed_does_not_name_the_failure_it_died_of(
        self,
    ) -> None:
        """console.log(e.stack) printed a frame of the caught error; the script then died of its own error"""
        device = Device(**{"tap-label": MISS})
        code, out, broker, adopted = self.finish(
            'try { d.tap("x") } catch (e) { console.log(String(e) + "\\n" + e.stack) }\nthrow new Error("my own bug")',
            device,
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(adopted, out)
        self.assertIsNone(broker.first_failure)

    def test_what_the_script_prints_and_throws_never_names_a_call(self) -> None:
        """review r3: text in stdout, in an error message or in a stack is the script's, whatever it looks like"""
        forged = "FrostlineError: fake\\n    at failure-1 (frostline)"
        for name, ending in (
            (
                "own error with a forged FrostlineError in its message",
                f'throw new Error("boom\\n{forged}")',
            ),
            (
                "printed FrostlineError, then a thrown string",
                'console.log(String(e) + "\\n" + e.stack); throw "not-an-error"',
            ),
            (
                "printed FrostlineError, then null",
                'console.log(String(e) + "\\n" + e.stack); throw null',
            ),
            (
                "printed FrostlineError, then a custom error",
                'console.log(String(e) + "\\n" + e.stack); class Problem extends Error { constructor() { super("failed"); this.name = "MyProblem" } } throw new Problem()',
            ),
            (
                "an error that sets the properties of a FrostlineError",
                'const f = new Error("x"); f.name = "FrostlineError"; f.failure_id = 1; f.code = "not-found"; throw f',
            ),
            (
                "a subclass built with a forged reply",
                'class Fake extends FrostlineError {} throw new Fake("tap", {ok: false, error: "not-found", message: "x", failure_id: 1})',
            ),
            (
                "an object with the prototype of FrostlineError",
                "throw Object.assign(Object.create(FrostlineError.prototype), {failure_id: 1, code: 'not-found'})",
            ),
            (
                "a plain object that looks like one",
                'throw {name: "FrostlineError", failure_id: 1, kind: "frostline"}',
            ),
        ):
            with self.subTest(name):
                code, out, broker, adopted = self.finish(
                    'let e; try { d.tap("x") } catch (caught) { e = caught }\n'
                    + ending,
                    Device(**{"tap-label": MISS}),
                )
                self.assertNotEqual(code, 0)
                self.assertFalse(adopted, out)
                self.assertIsNone(broker.first_failure)
                assert broker.uncaught is not None
                self.assertEqual(broker.uncaught["kind"], "other")

    def test_a_script_that_reports_a_failure_itself_and_ends_normally_fails_nothing(
        self,
    ) -> None:
        code, out, broker = run(
            'try { d.tap("x") } catch (e) {}\ncall("uncaught", {failure_id: 1, kind: "frostline"}); return "fine"',
            Device(**{"tap-label": MISS}),
        )
        self.assertEqual(
            (code, out.strip()), (0, "fine"), out
        )  # run_script adopts only when the worker failed
        self.assertIsNone(broker.first_failure)

    def test_the_last_report_is_the_one_that_counts(self) -> None:
        code, out, broker, adopted = self.finish(
            'try { d.tap("x") } catch (e) {}\ncall("uncaught", {failure_id: 1, kind: "frostline"}); throw new Error("mine")',
            Device(**{"tap-label": MISS}),
        )
        self.assertFalse(adopted, out)

    def test_an_uncaught_error_whose_record_was_forgotten_adopts_nothing_else(
        self,
    ) -> None:
        """only the last MAX_KEPT_FAILURES failures are kept: an older one is script-error, never another call's failure"""
        code, out, broker, adopted = self.finish(
            'let first; try { d.tap("a") } catch (e) { first = e }\n'
            'for (let i = 0; i < 70; i++) { try { d.tap("b") } catch (e) {} }\nthrow first',
            Device(**{"tap-label": MISS}),
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(adopted, out)
        self.assertIsNone(broker.first_failure)

    def test_a_report_naming_a_call_that_never_failed_adopts_nothing(self) -> None:
        broker = RUN.Broker(Device(), run_id="r-un", device="d1", journal=False)
        broker.handle(
            {"op": "uncaught", "args": {"failure_id": 99, "kind": "frostline"}}
        )
        self.assertFalse(broker.adopt_uncaught())

    def test_a_malformed_report_is_refused_and_ends_nothing(self) -> None:
        broker = RUN.Broker(Device(), run_id="r-un", device="d1", journal=False)
        for args in (
            {"failure_id": 1},
            {"failure_id": "1", "kind": "frostline"},
            {"failure_id": None, "kind": "frostline"},
            {"failure_id": 1, "kind": "other"},
            {"failure_id": 1, "kind": "frostline", "extra": 1},
            None,
        ):
            with self.subTest(args=args):
                self.assertEqual(
                    broker.handle({"op": "uncaught", "args": args})["error"], "usage"
                )
        self.assertIsNone(broker.uncaught)
        self.assertIsNone(broker.first_failure)

    def test_a_report_after_the_run_stopped_is_still_taken_and_not_charged(
        self,
    ) -> None:
        broker = RUN.Broker(
            Device(), run_id="r-un", device="d1", journal=False, max_calls=1
        )
        broker.handle({"op": "device", "args": {"path": "look", "options": {}}})
        broker.handle(
            {"op": "device", "args": {"path": "look", "options": {}}}
        )  # the call limit
        calls = broker.calls
        self.assertTrue(
            broker.handle(
                {"op": "uncaught", "args": {"failure_id": None, "kind": "other"}}
            )["ok"]
        )
        self.assertEqual(
            (broker.calls, broker.uncaught),
            (calls, {"failure_id": None, "kind": "other"}),
        )

    def test_a_real_uncaught_error_with_a_multiline_message_is_the_failure_that_killed_the_script(
        self,
    ) -> None:
        message = "first line\nRuntimeError: detail from the device\n    at failure-9 (device)"
        device = Device(**{"tap-label": {**MISS, "message": message}})
        code, out, broker, adopted = self.finish('d.tap("x")', device)
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(
            (broker.first_failure["id"], broker.first_failure["message"]), (1, message)
        )

    def test_the_uncaught_error_names_its_own_call_whatever_was_printed_before(
        self,
    ) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker, adopted = self.finish(
            'try { d.tap("a") } catch (e) { console.log(e.stack) }\nconsole.log("    at failure-1 (forged)")\nd.tap("b")',
            device,
        )
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["id"], 2)

    def test_a_caught_real_error_thrown_again_later_is_still_that_call(self) -> None:
        device = Device(**{"tap-label": MISS})
        code, out, broker, adopted = self.finish(
            'let first; try { d.tap("a") } catch (e) { first = e }\ntry { d.tap("b") } catch (e) {}\nthrow first',
            device,
        )
        self.assertTrue(adopted, out)
        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["id"], 1)

    def test_a_value_the_script_returns_is_printed_as_before(self) -> None:
        code, out, _ = run("return {a: 1}", Device())
        self.assertEqual((code, out.strip()), (0, '{"a":1}'))


@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU") and _worker(),
    "requires a built frostline-goru worker",
)
class UncaughtInTheWorker(unittest.TestCase):
    """the report travels the real bridge: run_script's result, in the contained QuickJS worker (review r3)"""

    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-un-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def outcome(
        self, script: str, message: str | None = None
    ) -> tuple[bool, str | None, str | None]:
        device = Device(
            **{"tap-label": {**MISS, **({"message": message} if message else {})}},
            look={"ok": True, "cmd": "look", "rows": []},
        )
        result = RUN.run_script(
            script, device, device="d1", journal=False, goru_bin=str(_worker())
        )
        return (
            result["ok"],
            result.get("error"),
            (result.get("failed_call") or {}).get("verb"),
        )

    def test_a_real_uncaught_error_is_the_runs_failure_even_with_a_multiline_message(
        self,
    ) -> None:
        self.assertEqual(self.outcome('d.tap("x")'), (False, "not-found", "tap"))
        self.assertEqual(
            self.outcome(
                'd.tap("x")',
                message="first\nRuntimeError: detail\n    at failure-9 (x)",
            ),
            (False, "not-found", "tap"),
        )

    def test_the_reviewers_three_repros_are_script_errors(self) -> None:
        caught = 'try { d.tap("x") } catch (e) { console.log(String(e) + "\\n" + e.stack) }\n'
        for name, script in (
            (
                "forged error message",
                'try { d.tap("x") } catch (e) {}\nthrow new Error("boom\\nFrostlineError: fake\\n    at failure-1 (frostline)")',
            ),
            ("printed error, thrown string", caught + 'throw "not-an-error"'),
            ("printed error, thrown null", caught + "throw null"),
            (
                "printed error, custom error",
                caught
                + 'class P extends Error { constructor() { super("f"); this.name = "MyProblem" } } throw new P()',
            ),
        ):
            with self.subTest(name):
                self.assertEqual(self.outcome(script), (False, "script-error", None))


class Examples(unittest.TestCase):
    """the example scripts run as written"""

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_try_then_branch(self) -> None:
        script = (EXAMPLES / "try-then-branch.js").read_text()
        for tap, want in (
            ({"ok": True, "cmd": "tap-label"}, "tapped"),
            (MISS, "not on this screen"),
        ):
            with self.subTest(want=want):
                code, out, broker = run(script, Device(**{"tap-label": tap}))
                self.assertEqual((code, out.strip()), (0, want), out)
                self.assertIsNone(broker.first_failure)


if __name__ == "__main__":
    unittest.main()
