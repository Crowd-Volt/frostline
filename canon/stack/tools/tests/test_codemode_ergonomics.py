"""Code mode answers the way agents write (agent-checks round 2: the five costliest patterns in the three-arm eval).

1. a refused d.verb names the argument and prints the accepted shape (was "verb arguments or artifacts were refused");
2. search and fl.d.ts describe every call and give its declaration;
3. top-level return and await work (the script is an async function body);
4. d.* calls are synchronous, their results can be awaited or chained, and an unknown name answers with the one to use;
5. d.wait honours its timeout on a still screen (wait-for's still stop is opt-in, #1313).
Plus the motion route takes what agents write (task 36) and tap-label never taps under the status bar (#1290).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import frostline_mcp as MCP  # noqa: E402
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
            "tap-label",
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
            self.assertEqual(translate("tap-label", written), want, written)
        self.assertEqual(
            translate("tap-label", ["Save"]), translate("tap-label", {"pos": ["Save"]})
        )

    def test_a_refusal_names_the_argument_and_the_shape(self) -> None:
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("tap-label", {"pos": ["Save"], "expect_visble": "Saved"})
        error = caught.exception
        self.assertEqual(error.argument, "expect_visble")
        self.assertIn('flags["expect-visible"]', error.did_you_mean)
        assert error.accepted is not None
        self.assertTrue(
            error.accepted.startswith('d.verb("tap-label", {pos: [string], flags?: {')
        )
        self.assertIn('"wait"?: number', error.accepted)
        self.assertIn("Accepted:", str(error))
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("tap-lable", {"pos": ["Save"]})
        self.assertIn("tap-label", caught.exception.did_you_mean)
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("wait-stable", {"pos": ["soon"]})
        self.assertEqual(caught.exception.argument, "pos[0]")

    def test_a_guest_value_is_never_echoed(self) -> None:
        with self.assertRaises(VERBS.VerbArgsError) as caught:
            translate("tap-label", {"pos": ["Save"], "--secret=hunter2 x": 1})
        self.assertNotIn("hunter2", str(caught.exception))
        self.assertEqual(caught.exception.argument, "<an option>")

    def test_the_broker_reply_carries_the_fields(self) -> None:
        broker = RUN.Broker(
            lambda *a, **k: {"ok": True}, run_id="r-test", journal=False
        )
        reply = broker.handle(
            {
                "op": "verb",
                "args": {"name": "tap-label", "args": {"pos": ["Go"], "element": "x"}},
            }
        )
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "usage")
        self.assertEqual(reply["argument"], "element")
        self.assertIn('d.verb("tap-label"', reply["accepted"])
        self.assertNotIn("verb arguments or artifacts were refused", reply["message"])


class MotionRoute(unittest.TestCase):
    """task 36: the motion calls the agents wrote, each refused before"""

    def test_motion_as_agents_write_it(self) -> None:
        self.assertEqual(translate("motion", {"pos": ["stop"]})[:2], ["motion", "stop"])
        self.assertTrue(translate("motion", {"pos": ["stop"]})[2].endswith("/motion"))
        self.assertTrue(
            translate("motion", {"pos": ["stop", "/tmp/mp_before"]})[2].endswith(
                "/mp_before"
            )
        )
        analyze = translate("motion", {"pos": ["analyze"], "element": "EaseInOut"})
        self.assertEqual(analyze, ["motion", "analyze", "--element=EaseInOut"])
        self.assertEqual(
            translate("wait-stable", {"pos": ["800"], "timeout": 5}),
            ["wait-stable", "--timeout=5", "800"],
        )


class TypedCalls(unittest.TestCase):
    def test_unknown_keys_are_named_with_the_declaration(self) -> None:
        broker = RUN.Broker(
            lambda *a, **k: {"ok": True}, run_id="r-test", journal=False
        )
        reply = broker.handle({"op": "type", "args": {"text": "hi", "into": "Name"}})
        self.assertFalse(reply["ok"])
        self.assertIn("d.type does not take into", reply["message"])
        self.assertEqual(reply["accepted"], RUN.call_declaration("type"))
        self.assertIn("target?: string", reply["accepted"])

    def test_every_call_is_described_and_declared(self) -> None:
        calls = RUN.code_calls()
        self.assertEqual(
            [name for name, call in calls.items() if not call.get("doc")], []
        )
        for name in ("tap", "type", "wait"):
            found = [
                op
                for op in MCP.search({"query": name})["operations"]
                if op["operation"] == "d." + name
            ]
            self.assertEqual(len(found), 1, name)
            self.assertTrue(found[0]["description"])
            self.assertEqual(found[0]["declaration"], RUN.call_declaration(name))
        self.assertIn("{label: string", RUN.call_declaration("tap") or "")
        verb = [
            op
            for op in MCP.search({"query": "motion"})["operations"]
            if op.get("verb") == "motion"
        ]
        self.assertTrue(
            verb[0]["declaration"].startswith(
                'd.verb("motion", {pos: ["start" | "stop"'
            )
        )
        types = RUN.typescript_declaration()
        self.assertIn("top-level await and return work", types)
        self.assertIn(calls["wait"]["doc"], types)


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
            "const frames = []; globalThis.call = (op, args) => { frames.push([op, args]);"
            " return op === 'look' ? {ok: true, rows: []} : {ok: true, op}; };"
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
        self.assertEqual(frames, [["look", {}]])

    def test_short_forms_and_aliases(self) -> None:
        code, _, frames = self.run_guest(
            'd.tap("Save"); d.tap(120, 300); d.type("hi", {into: "Name", submit: true}); d.wait("Done", {timeout: 30});'
            ' d.key("return"); d.type({text: "x", into: "Name", submit: false}); d.wait({for: "Done"});'
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            frames,
            [
                ["tap", {"label": "Save"}],
                ["tap", {"x": 120, "y": 300}],
                ["type", {"text": "hi", "submit": "return", "target": "Name"}],
                ["wait", {"label": "Done", "timeout": 30}],
                ["key", {"name": "return"}],
                ["type", {"text": "x", "target": "Name"}],
                ["wait", {"label": "Done"}],
            ],
        )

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
        for name, use in (
            ("tapLabel", "use d.tap({label})"),
            ("openUrl", "use d.open_url({url})"),
            ("lok", "use d.look ("),
            ("waitFor", "use d.wait({label, timeout})"),
        ):
            code, out, frames = self.run_guest(f'd.{name}({{label: "x"}})')
            self.assertNotEqual(code, 0)
            self.assertIn(f"d.{name} is not a device operation; {use}", out)
            self.assertEqual(frames, [])
        code, out, _ = self.run_guest(
            "return [typeof d.then, typeof d.toJSON, Object.keys(d).includes('tap')]"
        )
        self.assertEqual(json.loads(out), ["undefined", "undefined", True])

    def test_wrong_shapes_fail_with_the_declaration_not_a_malformed_frame(self) -> None:
        code, out, frames = self.run_guest('d.tap(["Save"])')
        self.assertNotEqual(code, 0)
        self.assertIn("d.tap takes one object. Accepted: d.tap({x: number", out)
        self.assertEqual(frames, [])
        code, out, _ = self.run_guest("setTimeout(() => 1, 100)")
        self.assertIn("Wait for a condition with d.wait({label, timeout})", out)

    def test_watch_takes_a_synchronous_callback(self) -> None:
        code, out, frames = self.run_guest(
            'return d.watch({target: "Card", during: () => d.tap({label: "Go"})}).ok'
        )
        self.assertEqual((code, out.strip()), (0, "true"))
        self.assertEqual([op for op, _ in frames], ["watch", "tap", "watch"])
        code, out, _ = self.run_guest(
            'd.watch({target: "Card", during: async () => { await d.tap({label: "Go"}); }})'
        )
        self.assertIn("without async or await", out)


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
            "const r = d.rows();\nreturn {n: r.rows.length}", exec_cli, journal=False
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stdout"].strip(), '{"n":0}')
        result = RUN.run_script("\nd.tapLabel({label: 'x'})", exec_cli, journal=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "script-error")
        self.assertIn(
            "d.tapLabel is not a device operation; use d.tap({label})",
            result["message"],
        )
        self.assertIn("<run>:2", result["message"])


if __name__ == "__main__":
    unittest.main()
