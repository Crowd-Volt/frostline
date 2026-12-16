"""Code mode answers the way agents write (agent-checks round 2: the five costliest patterns in the three-arm eval).

1. a malformed CLI step names the argument and prints the accepted shape (was "verb arguments or artifacts were refused");
2. search and fl.d.ts describe every call and give its declaration;
3. top-level return and await work (the script is an async function body);
4. d.* calls are synchronous, their results can be awaited or chained, and an unknown name answers with the one to use;
5. d.wait honours its timeout on a still screen (wait-for's still stop is opt-in, #1313).
Plus the motion calls agents wrote (task 36) are d.record now and tap-label never taps under the status bar (#1290).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import frostline_run as RUN  # noqa: E402
import frostline_run_verbs as VERBS  # noqa: E402

ROOT = Path()
_HOLD: list[tempfile.TemporaryDirectory] = []


def setUpModule() -> None:
    global ROOT
    _HOLD.append(tempfile.TemporaryDirectory(prefix="fl-cm-"))
    ROOT = Path(_HOLD[0].name)


def tearDownModule() -> None:
    while _HOLD:
        _HOLD.pop().cleanup()


def translate(name: str, args: Any) -> list[str]:  # noqa: ANN401
    return VERBS.translate(name, args, ROOT, None, None)[1]  # type: ignore[arg-type]


class VerbArguments(unittest.TestCase):
    def test_flags_where_agents_put_them(self) -> None:
        want = translate(
            "tap",
            {"pos": ["Save"], "flags": {"wait": 5, "expect-visible": ["Saved"]}},
        )
        for written in (
            {
                "pos": ["Save"],
                "wait": 5,
                "expect-visible": "Saved",
            },  # top level, one string for a list flag
            {"pos": ["Save"], "wait": 5, "expect_visible": ["Saved"]},  # snake_case
            {
                "pos": ["Save"],
                "opts": {"wait": 5, "expectVisible": "Saved"},
            },  # opts, camelCase
            {
                "pos": "Save",
                "wait": "5",
                "expect-visible": "Saved",
            },  # a bare pos and a quoted number
        ):
            self.assertEqual(translate("tap", written), want, written)
        self.assertEqual(
            translate("tap", ["Save"]), translate("tap", {"pos": ["Save"]})
        )

    def test_a_refusal_names_the_argument_and_the_shape(self) -> None:
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("tap", {"pos": ["Save"], "expect_visble": "Saved"})
        error = caught.exception
        self.assertEqual(error.argument, "expect_visble")
        self.assertIn('flags["expect-visible"]', error.did_you_mean)
        assert error.accepted is not None
        self.assertTrue(
            error.accepted.startswith(
                "tap step: {pos: [number | string?, number?], flags?: {"
            )
        )
        self.assertIn('"wait"?: number', error.accepted)
        self.assertIn("Accepted:", str(error))
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("tapp", {"pos": ["Save"]})
        self.assertIn("tap", caught.exception.did_you_mean)
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("swipe", {"pos": ["soon"]})
        self.assertEqual(caught.exception.argument, "pos[0]")

    def test_a_guest_value_is_never_echoed(self) -> None:
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("tap", {"pos": ["Save"], "--secret=hunter2 x": 1})
        self.assertNotIn("hunter2", str(caught.exception))
        self.assertEqual(caught.exception.argument, "<an option>")

    def test_untyped_bridge_operation_is_rejected(self) -> None:
        cli = mock.Mock()
        broker = RUN.Broker(cli, run_id="r-test", journal=False)
        reply = broker.handle({"op": "verb", "args": {"name": "tap"}})
        self.assertEqual(reply["error"], "usage")
        cli.assert_not_called()


class CallLimit(unittest.TestCase):
    def test_every_script_search_counts_toward_the_call_limit(self) -> None:
        """REVIEW-1795 N4: each search() starts a front process, so a loop of them must run into the run's call limit."""
        asked = []
        broker = RUN.Broker(mock.Mock(), run_id="r-test", journal=False, max_calls=3)
        with mock.patch.object(
            RUN, "catalog_search", side_effect=lambda a, _names: asked.append(a) or {}
        ):
            replies = [
                broker.handle({"op": "search", "args": {"query": "tap"}})
                for _ in range(5)
            ]
        self.assertEqual(
            [reply.get("error") for reply in replies],
            [None, None, None, "call-limit", "run-stopped"],
        )
        self.assertEqual((len(asked), RUN.MAX_CALLS), (3, 2000))


class MotionRoute(unittest.TestCase):
    """task 36 wrote `motion start|stop`; both moved to d.record({layers: true, during}) (DESIGN-8d), as did `watch`"""

    def test_motion_as_agents_write_it(self) -> None:
        for verb, pos in (
            ("motion", ["stop"]),
            ("motion", ["start"]),
            ("watch", ["Card"]),
        ):
            with (
                self.subTest(verb=verb, pos=pos),
                self.assertRaises(VERBS.VerbArgsError),
            ):
                translate(verb, {"pos": pos})
        self.assertEqual(
            translate("wait", {"pos": ["Home"], "timeout": 5}),
            ["wait", "--timeout=5", "Home"],
        )


class TypedCalls(unittest.TestCase):
    def test_unknown_keys_are_named_with_the_declaration(self) -> None:
        broker = RUN.Broker(
            lambda *a, **k: {"ok": True}, run_id="r-test", journal=False
        )
        reply = broker.handle(
            {
                "op": "device",
                "args": {
                    "path": "type",
                    "options": {"text": "hi", "target": "Name"},
                },
            }
        )
        self.assertEqual(reply["error"], "usage")
        self.assertEqual(reply["argument"], "target")
        self.assertEqual(reply["accepted"], RUN.call_declaration("type"))

    def test_every_call_is_described_and_declared(self) -> None:
        from frostline_code_mode import entries

        for entry in entries():
            path = entry["path"]
            self.assertTrue(entry["description"])
            self.assertEqual(entry["signature"], RUN.call_declaration(path[2:]))
            self.assertIn(
                entry["signature"].split(".")[-1],
                (Path(RUN.__file__).with_name("fl.d.ts").read_text(encoding="utf-8")),
            )

    def test_every_declared_short_form_is_one_the_prelude_takes(self) -> None:
        """12-11: push and privacy declared (bundle, payload) forms that type-checked and then threw at run time."""
        prelude = RUN.goru_prelude()
        table = re.search(
            r"const LEADING = Object\.freeze\(\{(.*?)\}\);", prelude, re.S
        )
        assert table is not None
        leading = {
            key.strip('"'): value
            for key, value in re.findall(r'("[\w.]+"|\w+): "(\w+)"', table.group(1))
        }
        self.assertEqual(leading.get("device.openUrl"), "url")
        # the prelude shapes these by hand (shaped, device handles, event handlers)
        own = {"tap", "swipe", "wait", "on", "when", "all"}
        for path, method in RUN.CODE.surface()["methods"].items():
            for overload in method.get("overloads") or []:
                first = overload.split(":", 1)[0].strip().rstrip("?")
                if not overload.strip() or first == "options" or path in own:
                    continue
                with self.subTest(path=path, overload=overload):
                    self.assertEqual(leading.get(path), first)
                    self.assertRegex(
                        overload, rf"^{first}: [^,]+(, options\??: \{{.*\}})?$"
                    )


class ScriptBody(unittest.TestCase):
    def test_the_wrapper_keeps_line_numbers(self) -> None:
        body = RUN.guest_body("d.look();\nreturn 1")
        self.assertTrue(body.startswith("(async () => {d.look();\nreturn 1\n})()"))

    def test_the_message_is_the_script_error(self) -> None:
        out = (
            "Possibly unhandled promise rejection: TypeError: d.tapLabel is not a device operation; use d.tap({label}).\n"
            "    at get (<run>:2:9)\n"
        )
        self.assertEqual(
            RUN.script_error_message(out),
            "TypeError: d.tapLabel is not a device operation; use d.tap({label}). at <run>:2:9",
        )
        self.assertEqual(
            RUN.script_error_message("Error: checking banner\n" + out),
            "TypeError: d.tapLabel is not a device operation; use d.tap({label}). at <run>:2:9",
        )
        self.assertIsNone(RUN.script_error_message("all fine\n"))


NODE = shutil.which("node")


@unittest.skipUnless(
    NODE,
    "node runs the guest prelude here; the worker (QuickJS) is covered with FROSTLINE_TEST_GORU",
)
class GuestPrelude(unittest.TestCase):
    """the prelude and script body as the worker joins them, with a fake bridge `call` that records each frame"""

    def run_guest(self, script: str) -> tuple[int, str, list]:
        bridge = (
            "const frames = []; globalThis.call = (op, args) => { if (op !== 'uncaught' && op !== 'clock') frames.push([op, args]);"
            " return args.path === 'look' ? {ok: true, rows: []} : {ok: true, op: args.path || op}; };"
            " process.on('exit', () => process.stdout.write('\\nFRAMES ' + JSON.stringify(frames)));\n"
        )
        source = bridge + RUN.goru_prelude() + RUN.guest_body(script)
        assert NODE is not None
        done = subprocess.run(
            [NODE, "-"], input=source, capture_output=True, text=True, timeout=30
        )
        out, _, frames = done.stdout.partition("\nFRAMES ")
        return done.returncode, out + done.stderr, json.loads(frames) if frames else []

    def test_return_and_await_at_the_top_level(self) -> None:
        code, out, frames = self.run_guest(
            "const r = await d.look();\nreturn {rows: r.rows.length}"
        )
        self.assertEqual((code, out.strip()), (0, '{"rows":0}'))
        self.assertEqual(frames, [["device", {"path": "look", "options": {}}]])

    def test_short_forms_and_aliases(self) -> None:
        code, _, frames = self.run_guest(
            'd.tap("Save"); d.tap(120, 300); d.type("hi", {into: "Name", submit: true}); d.wait("Done", {timeout: 30});'
            ' d.key("return"); d.type({text: "x", into: "Name", submit: false}); d.wait({text: "Done"});'
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            frames,
            [
                ["device", {"path": "tap", "options": {"target": "Save"}}],
                [
                    "device",
                    {"path": "tap", "options": {"target": {"x": 120, "y": 300}}},
                ],
                [
                    "device",
                    {
                        "path": "type",
                        "options": {"text": "hi", "submit": True, "into": "Name"},
                    },
                ],
                [
                    "device",
                    {"path": "wait", "options": {"label": "Done", "timeout": 30}},
                ],
                ["device", {"path": "key", "options": {"name": "return"}}],
                [
                    "device",
                    {
                        "path": "type",
                        "options": {"text": "x", "submit": False, "into": "Name"},
                    },
                ],
                ["device", {"path": "wait", "options": {"label": "Done"}}],
            ],
        )

    def test_saved_check_short_forms_preserve_options(self) -> None:
        code, out, frames = self.run_guest(
            'd.up("App", {minutes: 2}); d.look(); d.tap("Go", {wait: 3});'
            ' d.type("hello", {into: "Name"}); d.type("hi", {clear: true});'
            ' d.wait("Ready", {timeout: 4}); d.key("return", {count: 2});'
            " d.swipe(10, 20, 30, 40, 250);"
            ' d.record({target: "Card", during: () => d.tap(10, 20)}); d.down();'
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            frames,
            [
                ["device", {"path": "up", "options": {"app": "App", "minutes": 2}}],
                ["device", {"path": "look", "options": {}}],
                ["device", {"path": "tap", "options": {"target": "Go", "wait": 3}}],
                [
                    "device",
                    {"path": "type", "options": {"text": "hello", "into": "Name"}},
                ],
                ["device", {"path": "type", "options": {"text": "hi", "clear": True}}],
                [
                    "device",
                    {"path": "wait", "options": {"label": "Ready", "timeout": 4}},
                ],
                ["device", {"path": "key", "options": {"name": "return", "count": 2}}],
                [
                    "device",
                    {
                        "path": "swipe",
                        "options": {"x1": 10, "y1": 20, "x2": 30, "y2": 40, "ms": 250},
                    },
                ],
                ["record", {"target": "Card", "action": "start"}],
                ["device", {"path": "tap", "options": {"target": {"x": 10, "y": 20}}}],
                ["record", {"action": "stop"}],
                ["device", {"path": "down", "options": {}}],
            ],
        )

    def test_retired_dispatch_points_to_search(self) -> None:
        rc, out, frames = self.run_guest('d["verb"]()')
        self.assertNotEqual(rc, 0)
        self.assertIn('Use search("query") to find a typed method', out)
        self.assertNotIn("Accepted: d.key", out)
        self.assertEqual(frames, [])

    def test_results_await_and_chain(self) -> None:
        code, out, _ = self.run_guest(
            'const a = await d.tap({label: "A"}); const b = await d.tap({label: "B"}).catch(e => null);'
            ' const c = await d.tap({label: "C"}).then(r => r.op); return [a.op, b.op, c, JSON.stringify(a)]'
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out), ["tap", "tap", "tap", '{"ok":true,"op":"tap"}']
        )

    def test_an_unknown_name_answers_with_the_one_to_use(self) -> None:
        """The DJ team, 11-29: a wrong name listed declarations but not what to write. CLI verbs have other names in a script."""
        for name, meant, declared in (
            ("wait_stable", "d.wait({still: true})", "wait"),
            (
                "waitStable",
                None,
                "wait",
            ),  # a removed name (removed_verbs.json code_mode) says what does its job now
            ("waitFor", None, "wait"),
            ("screenshot", None, "look"),
            ("openUrl", 'd.device.openUrl("URL")', "device.openUrl"),
            ("openurll", "d.device.openUrl", "device.openUrl"),
            ("lok", "d.look", "look"),
            ("probe", "d.net.probe", "net.probe"),
            ("frame.stpe", "d.frame.step", "frame.step"),
            ("device.open_url", "d.device.openUrl", "device.openUrl"),
        ):
            with self.subTest(name=name):
                code, out, frames = self.run_guest(
                    "d" + (name if name.startswith("[") else "." + name) + "()"
                )
                self.assertNotEqual(code, 0)
                shown = name[2:-2] if name.startswith("[") else name
                self.assertIn(
                    f"d.{shown} is not a device method; did you mean {meant}"
                    if meant
                    else f"d.{shown} is now d.{declared}",
                    out,
                )
                self.assertIn(
                    "Accepted: " + (RUN.call_declaration(declared) or ""), out
                )
                self.assertEqual(frames, [])
        code, out, _ = self.run_guest("d.frame.foo()")
        self.assertIn(
            'd.frame.foo is not a device method; d.frame has freeze, step, resume, status, stats; search("foo")',
            out,
        )
        code, out, _ = self.run_guest("d.quux()")
        self.assertIn(
            'TypeError: d.quux is not a device method; search("quux") finds typed methods\n',
            out,
        )
        code, out, _ = self.run_guest(
            "return [typeof d.then, typeof d.toJSON, Object.keys(d).includes('tap')]"
        )
        self.assertEqual(json.loads(out), ["undefined", "undefined", True])

    def test_every_suggested_call_names_a_documented_method(self) -> None:
        """a suggestion must not send the script to a method that does not exist"""
        table = json.dumps(RUN.CODE.surface()["guesses"])
        documented = {entry["path"][2:] for entry in RUN.CODE.entries()}
        suggested = set(re.findall(r"\bd\.([A-Za-z]+(?:\.[A-Za-z]+)?)\(", table))
        self.assertEqual(suggested - documented, set())
        self.assertGreater(len(suggested), 15)

    def test_one_required_string_can_come_first_on_every_method(self) -> None:
        """The DJ team, 11-29: key took a string, openUrl only an object. One rule, applied to every method of the catalog."""
        surface = RUN.CODE.surface()
        types = surface["types"]

        def text(shape: object) -> bool:
            if isinstance(shape, list):
                return all(text(part) for part in shape)
            if not isinstance(shape, str):
                return False
            return (
                shape == "string"
                or shape.startswith('"')
                or (shape in types and text(types[shape]))
            )

        rule = {}
        for path, method in surface["methods"].items():
            if (
                "capability" in method
                or not isinstance(method["args"], dict)
                or path == "on"
            ):
                continue
            required = [key for key in method["args"] if not key.endswith("?")]
            if len(required) == 1 and text(method["args"][required[0]]):
                rule[path] = required[0]
        self.assertGreater(len(rule), 12)
        code, out, frames = self.run_guest(
            "".join(
                f'd.{path}("v"); d.{path}({{{key}: "v"}});'
                for path, key in rule.items()
            )
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            frames,
            [
                ["device", {"path": path, "options": {key: "v"}}]
                for path, key in rule.items()
                for _ in range(2)
            ],
        )
        declared = Path(RUN.__file__).with_name("fl.d.ts").read_text(encoding="utf-8")
        for path, key in rule.items():
            with self.subTest(declared=path):
                self.assertRegex(
                    declared,
                    rf"\b{path.split('.')[-1]}\({key}: [^;\n]*(, options\??: \{{.*)?\)",
                )
        code, _, frames = self.run_guest(
            'd.device.openUrl("app://x", {wait: 2}); d.net.probe("https://h/", {timeout: 5});'
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [row[1]["options"] for row in frames],
            [{"url": "app://x", "wait": 2}, {"url": "https://h/", "timeout": 5}],
        )

    def test_wrong_shapes_fail_with_the_declaration_not_a_malformed_frame(self) -> None:
        code, out, frames = self.run_guest('d.tap("Save", [])')
        self.assertNotEqual(code, 0)
        self.assertIn("Accepted: " + (RUN.call_declaration("tap") or ""), out)
        self.assertEqual(frames, [])
        code, out, _ = self.run_guest("setInterval(() => 1, 100)")
        self.assertIn(
            "Loop instead: for (let i = 0; i < n; i++) { d.wait({ms: 100}); ... }", out
        )

    def test_record_takes_a_synchronous_callback(self) -> None:
        code, out, frames = self.run_guest(
            'return d.record({target: "Card", during: () => d.tap({label: "Go"})}).ok'
        )
        self.assertEqual((code, out.strip()), (0, "true"))
        self.assertEqual([op for op, _ in frames], ["record", "device", "record"])
        code, out, _ = self.run_guest(
            'd.record({target: "Card", during: async () => { await d.tap({label: "Go"}); }})'
        )
        self.assertIn("runs its callback synchronously", out)


@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU"), "requires a built frostline-goru worker"
)
class WorkerScriptBody(unittest.TestCase):
    """the same body in the contained QuickJS worker"""

    def test_return_and_unknown_names_in_the_worker(self) -> None:
        calls = []

        def exec_cli(argv: list, run_id: str, **_: object) -> dict:
            calls.append(argv)
            return {"ok": True, "rows": []}

        result = RUN.run_script(
            "const r = d.look();\nreturn {n: r.rows.length}",
            exec_cli,
            journal=False,
            goru_bin=os.environ["FROSTLINE_TEST_GORU"],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stdout"].strip(), '{"n":0}')
        result = RUN.run_script(
            "\nd.tapLabel({label: 'x'})",
            exec_cli,
            journal=False,
            goru_bin=os.environ["FROSTLINE_TEST_GORU"],
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "usage")
        self.assertEqual(result["accepted"], RUN.call_declaration("tap"))
        self.assertIn("<run>:2", result["message"])

    def test_direct_namespace_failures_are_recoverable(self) -> None:
        calls = []

        def exec_cli(argv: list[str], run_id: str, **_: object) -> dict:
            calls.append(
                " ".join(argv[1:3]) if argv[1] in ("net", "device") else argv[1]
            )
            if argv[1] == "status":
                return {"ok": True, "state": "ready"}
            return {"ok": False, "cmd": argv[1], "error": "timeout"}

        result = RUN.run_script(
            """
            const errors = [];
            for (const call of [
                () => d.net.probe({url:"https://example.test"}), () => d.device.rotate({orientation:"portrait"}),
                () => d.device.appearance({style:"dark"}), () => d.device.openUrl({url:"example:fixture"}),
                () => d.device.list()
            ]) { try { call() } catch (e) { errors.push(e.code) } }
            return {errors, state: d.status().state};
            """,
            exec_cli,
            journal=False,
            goru_bin=os.environ["FROSTLINE_TEST_GORU"],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            json.loads(result["stdout"]), {"errors": ["timeout"] * 5, "state": "ready"}
        )
        self.assertEqual(
            calls,
            [
                "net probe",
                "device rotate",
                "device appearance",
                "device open-url",
                "device list",
                "status",
            ],
        )


if __name__ == "__main__":
    unittest.main()


class UpRequires(unittest.TestCase):
    def test_up_passes_requires_on_for_the_core_to_check(self) -> None:
        """d.up(app, {requires}) is up --requires: the core refuses before the launch."""
        broker = RUN.Broker(mock.Mock(), run_id="r-test", journal=False)
        argv, _, _ = broker._translate(
            "up", {"app": "Demo", "requires": "push,keychain"}
        )
        self.assertEqual(argv, ["up", "--requires", "push,keychain", "Demo"])
        with self.assertRaises(ValueError):
            broker._translate("up", {"app": "Demo", "requires": ["push"]})


class LookNow(unittest.TestCase):
    def test_look_now_passes_now_on_and_a_plain_look_does_not(self) -> None:
        """d.look({now: true}) is look --now: the core reads the screen without the settle wait (agent-loop-2)."""
        broker = RUN.Broker(mock.Mock(), run_id="r-test", journal=False)
        self.assertEqual(broker._translate("look", {"now": True})[0], ["look", "--now"])
        self.assertEqual(
            broker._translate("look", {"raw": True, "now": True})[0],
            ["look", "--raw", "--now"],
        )
        self.assertEqual(broker._translate("look", {})[0], ["look"])
