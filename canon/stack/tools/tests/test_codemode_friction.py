"""Code Mode friction pass (root 11-25, from the DJ agent on 4.37.19): each test names the item it proves.
The guest is node running the real prelude against a real Broker (codemode_bridge.py); the worker variant runs with
FROSTLINE_TEST_GORU (a built frostline-goru worker).
Run: python3 -m unittest canon/stack/tools/tests/test_codemode_friction.py"""

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import codemode_bridge as bridge  # noqa: E402
import frostline_run as RUN  # noqa: E402
from test_codemode_failures import MISS, Device  # noqa: E402
from test_goru_containment import _worker  # noqa: E402

TOOLS = HERE.parent
CANON = TOOLS.parents[1]
CAUGHT_THEN_GO_ON = (
    'let caught = null; try { d.tap("Definitely Not Here 123") } catch (e) { caught = e.code }\n'
    'const second = d.tap("Go"); return {caught, second: second.ok}'
)


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class Friction1CaughtTap(unittest.TestCase):
    def test_friction_1_a_caught_failed_tap_lets_the_next_call_succeed_and_the_run_is_ok(
        self,
    ) -> None:
        taps = iter([MISS, {"ok": True, "cmd": "tap-label", "label": "Go"}])
        device = Device(**{"tap-label": lambda argv: dict(next(taps))})
        code, out, broker = bridge.run_guest(CAUGHT_THEN_GO_ON, device)
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), {"caught": "not-found", "second": True})
        self.assertIsNone(broker.first_failure)  # the run's result: nothing ended it
        self.assertEqual(
            [v for v in device.verbs if v == "tap-label"], ["tap-label", "tap-label"]
        )


@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU") and _worker(),
    "requires a built frostline-goru worker",
)
class Friction1InTheWorker(unittest.TestCase):
    def test_friction_1_in_the_worker_the_run_reports_ok(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-fr-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))
        taps = iter([MISS, {"ok": True, "cmd": "tap-label", "label": "Go"}])
        device = Device(**{"tap-label": lambda argv: dict(next(taps))})
        result = RUN.run_script(
            CAUGHT_THEN_GO_ON,
            device,
            device="d1",
            journal=False,
            goru_bin=str(_worker()),
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            json.loads(result["stdout"]), {"caught": "not-found", "second": True}
        )


def pause_call(ms: object) -> dict[str, Any]:
    return {"op": "device", "args": {"path": "wait", "options": {"ms": ms}}}


class Friction2ClockAndTimers(unittest.TestCase):
    """root 11-25 (correction): d.wait is the one way to wait (label, still, predicate, {ms}); timers throw with the d.wait to use"""

    def test_friction_2_the_docs_say_d_wait_is_the_one_way_to_wait(self) -> None:
        manifest = json.loads((TOOLS / "verbs.json").read_text())
        surface = manifest["code_mode"]["surface"]
        self.assertNotIn("sleep", surface["methods"])
        self.assertNotIn("until", surface["methods"])
        wait = surface["methods"]["wait"]["description"]
        self.assertTrue(wait.startswith("To wait for anything, use d.wait."))
        self.assertIn("d.wait(() => cond, {timeout, every})", wait)
        self.assertIn(
            "d.wait({ms: N}), last resort; prefer a label or a predicate", wait
        )
        time_rule = next(
            rule for rule in surface["conventions"] if rule.startswith("Time.")
        )
        self.assertIn("advance by themselves", time_rule)
        self.assertIn(
            "There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom",
            time_rule,
        )
        types = (TOOLS / "fl.d.ts").read_text()
        self.assertIn(
            "  wait(predicate: () => unknown, options?: { timeout?: number; every?: number }): FrostlineWait;",
            types,
        )
        self.assertIn("| { ms: number }): FrostlineWait;", types)
        skill = (CANON / "docs/agent/SKILL.md").read_text()
        self.assertIn(
            "To wait for anything, use d.wait. There are no timers: each d.* call blocks until the device answers, "
            "so a script runs top to bottom.",
            skill,
        )
        for form in (
            '`d.wait("Home")`',
            "`d.wait({still: true})`",
            "`d.wait(() => cond, {timeout, every})`",
            "`d.wait({ms: 500})`",
        ):
            self.assertIn(form, skill)

    def test_friction_2_a_pause_is_app_time(self) -> None:
        broker = RUN.Broker(Device(), run_id="r-fr", journal=False)
        started = time.monotonic()
        reply = broker.handle(pause_call(120))
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["waited_ms"], 120)
        self.assertGreaterEqual(time.monotonic() - started, 0.12)
        broker.time_scale = 3  # a --time-scale 3 device: 50 app ms is 150 host ms
        started = time.monotonic()
        self.assertTrue(broker.handle(pause_call(50))["ok"])
        self.assertGreaterEqual(time.monotonic() - started, 0.15)
        self.assertEqual(broker.handle(pause_call(-1))["error"], "usage")
        self.assertIsNone(broker.first_failure)

    def test_friction_2_a_pause_past_the_deadline_is_refused_at_once(self) -> None:
        broker = RUN.Broker(
            Device(),
            run_id="r-fr",
            journal=False,
            deadline=time.monotonic() + 1,
            timeout=45,
        )
        started = time.monotonic()
        refused = broker.handle(pause_call(5000))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(refused["error"], "timeout")
        self.assertIn(
            "d.wait({ms: 5000}) would end after the run's 45 s timeout",
            refused["message"],
        )
        self.assertIsNone(broker.first_failure)  # the script may catch it and finish

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_friction_2_the_four_forms_of_d_wait(self) -> None:
        device = Device(
            **{
                "wait-for": {"ok": True, "cmd": "wait-for", "label": "Home"},
                "wait-stable": {"ok": True, "cmd": "wait-stable"},
            }
        )
        code, out, broker = bridge.run_guest(
            'const label = d.wait("Home").ok; const still = d.wait({still: true}).ok;\n'
            "const t0 = Date.now(); const pause = d.wait({ms: 150}); const paused = Date.now() - t0;\n"
            "let n = 0; const met = d.wait(() => ++n >= 3 && {n}, {every: 0.25});\n"
            "let caught; try { d.wait(() => d.look().verdict === 'blank' && 'blank', {timeout: 0.2, every: 0.25}) }\n"
            "catch (e) { caught = {code: e.code, name: e.name, last: e.last, message: e.message} }\n"
            "let bad; try { d.wait(async () => true) } catch (e) { bad = e.message }\n"
            "return {label, still, waited: pause.waited_ms, paused, met: met.value, polls: met.polls, caught, bad}",
            device,
        )
        self.assertEqual(code, 0, out)
        result = json.loads(out)
        self.assertEqual(
            (result["label"], result["still"], result["waited"]), (True, True, 150)
        )
        self.assertGreaterEqual(result["paused"], 150)
        self.assertEqual((result["met"], result["polls"]), ({"n": 3}, 3))
        self.assertEqual(
            (
                result["caught"]["code"],
                result["caught"]["name"],
                result["caught"]["last"],
            ),
            ("timeout", "FrostlineError", False),
        )
        self.assertRegex(
            result["caught"]["message"],
            r"^d\.wait gave up after 0\.2 app s and \d+ poll\(s\); the predicate last returned false",
        )
        self.assertIn("pass a plain function, not an async one", result["bad"])
        self.assertIn("wait-for", device.verbs)
        self.assertIn("wait-stable", device.verbs)
        self.assertIsNone(broker.first_failure)

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_friction_2_timers_throw_with_the_d_wait_to_use(self) -> None:
        for script, text in (
            (
                "setTimeout(() => 1, 250)",
                "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: 250}) to pause, "
                "or d.wait(() => cond) to wait for a condition.",
            ),
            (
                "await new Promise(r => setTimeout(r, 500))",
                "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: 500}) "
                "to pause, or d.wait(() => cond) to wait for a condition.",
            ),
            (
                "async function pause() { await new Promise(r => setTimeout(r, 40)) } await pause()",
                "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: 40}) to pause",
            ),
            (
                "setTimeout(() => 1)",
                "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: N}) to pause",
            ),
            (
                "setInterval(() => 1, 100)",
                "setInterval is unavailable in Frostline scripts. Loop instead: "
                "for (let i = 0; i < n; i++) { d.wait({ms: 100}); ... }, or use d.wait(() => cond)",
            ),
        ):
            with self.subTest(script=script):
                code, out, _ = bridge.run_guest(script, Device())
                self.assertNotEqual(code, 0)
                self.assertIn(text, out)

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_friction_2_a_predicate_wait_cannot_spend_the_call_budget(self) -> None:
        """#1624 review 2: refused up front when it could poll more than half the calls left; every has a 0.25 s floor"""
        code, out, broker = bridge.run_guest(
            "const seen = [];\n"
            "for (const options of [{timeout: 600, every: 0.25}, {every: 0.1}]) {\n"
            "  try { d.wait(() => false, options) } catch (e) { seen.push(e.message) } }\n"
            "return seen",
            Device(),
        )
        self.assertEqual(code, 0, out)
        budget, floor = json.loads(out)
        self.assertIn(
            "could poll 2401 times (timeout 600 s / every 0.25 s), more than half of the 2000 calls left in this run; "
            "raise every or lower timeout",
            budget,
        )
        self.assertIn("takes every from 0.25 to 60 app seconds with a predicate", floor)
        self.assertEqual(broker.calls, 0)  # refused before any call

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_friction_2_a_predicate_wait_near_the_deadline_takes_one_last_look(
        self,
    ) -> None:
        """#1624 review 3: the pause is clamped to the time left; with none left the predicate runs once more and the error
        is the predicate's timeout (with last), cut short by the run deadline, not a refused pause"""
        broker = RUN.Broker(
            Device(),
            run_id="r-fr",
            journal=False,
            deadline=time.monotonic() + 1.2,
            timeout=45,
        )
        code, out, _ = bridge.run_guest(
            "let n = 0;\n"
            "try { d.wait(() => { n++; return null }, {timeout: 30, every: 0.5}) }\n"
            "catch (e) { return {code: e.code, last: e.last, message: e.message, n} }",
            Device(),
            broker=broker,
        )
        self.assertEqual(code, 0, out)
        caught = json.loads(out)
        self.assertEqual((caught["code"], caught["last"]), ("timeout", None))
        self.assertRegex(
            caught["message"],
            r"^d\.wait gave up after [0-9.]+ app s and \d+ poll\(s\), cut short by the run deadline; "
            r"the predicate last returned null$",
        )
        self.assertNotIn("d.wait({ms", caught["message"])
        self.assertGreaterEqual(caught["n"], 2)

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_friction_2_an_async_predicate_is_refused_before_any_call(self) -> None:
        """#1624 review 4: an async function is refused before the first call; a returned promise is caught, never left unhandled"""
        code, out, broker = bridge.run_guest(
            "const seen = [];\n"
            "try { d.wait(async () => true) } catch (e) { seen.push(e.message) }\n"
            "try { d.wait(() => Promise.reject(new Error('late'))) } catch (e) { seen.push(e.message) }\n"
            "return seen",
            Device(),
        )
        self.assertEqual(code, 0, out)
        not_async, promise = json.loads(out)
        self.assertIn("pass a plain function, not an async one", not_async)
        self.assertIn(
            "runs its predicate synchronously: it returned a Promise", promise
        )
        self.assertNotIn(
            "late", out.split("\n", 1)[-1]
        )  # no unhandled rejection printed
        self.assertEqual(broker.calls, 0)

    @unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
    def test_friction_2_the_clock_advances_without_calls(self) -> None:
        started = time.monotonic()
        code, out, broker = bridge.run_guest(
            "const t0 = Date.now(); let n = 0; while (Date.now() - t0 < 200 && n++ < 5e6) {} return Date.now() - t0",
            Device(),
        )
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(int(out), 200)  # Date.now() is not frozen during a run
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(broker.calls, 0)


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class Friction5ExpectMessage(unittest.TestCase):
    """the core message (test_expect.py pins its text) reaches the script whole, with the screen named once"""

    def test_friction_5_a_script_sees_what_was_expected_the_closest_label_and_the_screen(
        self,
    ) -> None:
        message = (
            "step 'expect': expected visible 'Submit order' within 2 s of app time; not met: visible 'Submit order' "
            "(closest on screen: 'Submit'). Screen shows: Home | Submit | Cancel"
        )
        device = Device(
            expect={
                "ok": False,
                "cmd": "expect",
                "error": "expectation",
                "message": message,
                "first_unmet": "visible 'Submit order'",
                "screen": {"labels": ["Home", "Submit", "Cancel"]},
            }
        )
        code, out, _ = bridge.run_guest(
            'try { d.expect({visible: "Submit order", timeout: 2}) } catch (e) { return {code: e.code, message: e.message} }',
            device,
        )
        self.assertEqual(code, 0, out)
        caught = json.loads(out)
        self.assertEqual(caught, {"code": "expectation", "message": message})


class Friction3Timeout(unittest.TestCase):
    def test_friction_3_the_default_is_300_s_everywhere_and_the_maximum_stays_600(
        self,
    ) -> None:
        self.assertEqual((RUN.DEFAULT_TIMEOUT_S, RUN.MAX_TIMEOUT_S), (300.0, 600.0))
        tools = json.loads(
            (CANON / "go/cli/codemode/testdata/mcp-tools.json").read_text()
        )
        execute = next(tool for tool in tools if tool["name"] == "execute")
        timeout = execute["inputSchema"]["properties"]["timeout"]
        self.assertEqual(
            (timeout["maximum"], timeout["description"]),
            (600.0, "Host seconds the script may run (default 300, up to 600)."),
        )
        limits = next(
            rule
            for rule in json.loads((TOOLS / "verbs.json").read_text())["code_mode"][
                "surface"
            ]["conventions"]
            if rule.startswith("Limits.")
        )
        self.assertIn("300 s of host time by default", limits)
        self.assertIn(
            "A script stops after 300 s of wall time by default",
            (CANON / "docs/agent/SKILL.md").read_text(),
        )
        self.assertNotRegex(
            (CANON / "docs/agent/SKILL.md").read_text(), r"stops (at|after) 60 s"
        )

    def test_friction_3_a_timeout_names_the_limit_it_hit_and_how_to_raise_it(
        self,
    ) -> None:
        advice = RUN.timeout_advice(45)
        self.assertEqual(
            advice,
            "45 s timeout (raise it with --timeout N for frostline run, or timeout for MCP execute; "
            "default 300 s, up to 600 s)",
        )
        broker = RUN.Broker(
            Device(),
            run_id="r-fr",
            journal=False,
            deadline=time.monotonic() - 1,
            timeout=45,
        )
        late: dict[str, Any] = broker.handle({"op": "rows"})
        self.assertEqual(late["error"], "timeout")
        self.assertEqual(
            late["message"], "the run reached its " + advice + " before this call"
        )
        source = (TOOLS / "frostline_run.py").read_text()
        self.assertIn("f'script ran past its {timeout_advice(timeout)}'", source)
        client = (TOOLS / "frostline_client_main.py").read_text()
        self.assertEqual(
            len(re.findall(r"RUN\.timeout_advice\(run_seconds\)", client)), 3
        )


if __name__ == "__main__":
    unittest.main()
