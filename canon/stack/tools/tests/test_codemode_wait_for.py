"""d.wait({for}) is `frostline wait --for` (root 12-14): the CLI's host conditions by their names, its wall-second timeout, and a
for that names no condition is a FrostlineError naming them, never a label wait. The guest is node running the real prelude
against a real Broker (codemode_bridge.py); the CLI is a recorder.
Run: python3 -m unittest canon/stack/tools/tests/test_codemode_wait_for.py"""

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

TOOLS = HERE.parent
CANON = TOOLS.parents[1]
CONDITIONS = (
    "first-ui",
    "ready",
    "device-gone",
    "cache-ready",
    "background-idle",
    "quiet",
)


class Recorder:
    """the CLI: answers wait --for as the core does, and records each command line and its wall budget"""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], object]] = []

    def __call__(
        self, argv: list[str], run_id: str, **kwargs: object
    ) -> dict[str, Any]:
        self.calls.append((argv, kwargs.get("max_seconds")))
        cond = argv[argv.index("--for") + 1] if "--for" in argv else None
        return {
            "ok": True,
            "cmd": argv[3],
            "for": cond,
            "waited_s": 1.5,
            "seen": {"busy": []},
        }

    def words(self) -> list[list[str]]:
        return [argv[3:] for argv, _ in self.calls]


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class WaitFor(unittest.TestCase):
    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-waitfor-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def run_guest(
        self,
        script: str,
        *,
        token_policy: dict[str, Any] | None = None,
        deadline: float | None = None,
    ) -> tuple[object, Recorder]:
        cli = Recorder()
        broker = (
            None
            if deadline is None
            else RUN.Broker(
                cli,
                run_id="r-wf",
                device="d1",
                journal=False,
                deadline=deadline,
                timeout=60,
            )
        )
        code, out, _ = bridge.run_guest(
            script, cli, broker=broker, token_policy=token_policy
        )
        self.assertEqual(code, 0, out)
        return json.loads(out), cli

    def test_for_quiet_is_wait_for_quiet_not_a_label_wait(self) -> None:
        reply, cli = self.run_guest(
            'const r = d.wait({for: "quiet", hold: 2}); return {for: r.for, waited_s: r.waited_s}'
        )
        self.assertEqual(
            cli.words(), [["wait", "--for", "quiet", "--hold", "2", "--timeout", "295"]]
        )
        self.assertNotIn("--", cli.calls[0][0])  # no label after --
        self.assertEqual(reply, {"for": "quiet", "waited_s": 1.5})
        self.assertEqual(cli.calls[0][1], 300)  # the verb answers its own timeout first

    def test_every_condition_and_the_two_that_take_a_word(self) -> None:
        script = "".join(f'd.wait({{for: "{c}", timeout: 7}});' for c in CONDITIONS)
        script += 'd.wait({for: ["run-done", "agent-1"], timeout: 20}); d.wait({for: ["file", "/var/tmp/out/done.json"]}); return 1'
        _, cli = self.run_guest(script)
        self.assertEqual(
            cli.words(),
            [["wait", "--for", c, "--timeout", "7"] for c in CONDITIONS]
            + [
                ["wait", "--for", "run-done", "agent-1", "--timeout", "20"],
                ["wait", "--for", "file", "/var/tmp/out/done.json", "--timeout", "295"],
            ],
        )

    def test_a_for_that_names_no_condition_throws_a_frostline_error_naming_them(
        self,
    ) -> None:
        bad = [
            '"Done"',
            '"run-done"',
            '["run-done"]',
            '["file", "--help"]',
            '["quiet", "x"]',
            "3",
            '{label: "x"}',
        ]
        script = (
            "const out = [];"
            f"for (const v of [{', '.join(bad)}]) {{ try {{ d.wait({{for: v}}); out.push(null) }}"
            " catch (e) { out.push({name: e.name, code: e.code, message: e.message}) } }"
            " return out"
        )
        reply, cli = self.run_guest(script)
        self.assertEqual(
            cli.calls, []
        )  # nothing was asked of the device: never a label wait
        assert isinstance(reply, list)
        self.assertEqual(len(reply), len(bad))
        for error in reply:
            self.assertEqual(
                (error["name"], error["code"]), ("FrostlineError", "unsupported"), error
            )
            for name in CONDITIONS:
                self.assertIn(f'"{name}"', error["message"])
            self.assertIn('["run-done", NAME] or ["file", PATH]', error["message"])

    def test_hold_goes_with_quiet_and_a_for_wait_takes_no_label(self) -> None:
        script = (
            "const out = [];"
            ' for (const o of [{for: "ready", hold: 5}, {for: "quiet", label: "Home"}]) {'
            " try { d.wait(o); out.push(null) } catch (e) { out.push(e.code) } } return out"
        )
        reply, cli = self.run_guest(script)
        self.assertEqual((reply, cli.calls), (["usage", "usage"], []))

    def test_the_timeout_fits_the_run(self) -> None:
        reply, cli = self.run_guest(
            'd.wait({for: "quiet"}); let code = null; try { d.wait({for: "quiet", timeout: 120}) } catch (e) { code = e.code }'
            " return [code]",
            deadline=time.monotonic() + 40,
        )
        self.assertEqual(
            reply, ["timeout"]
        )  # past the run's end: refused at once, and the script caught it
        self.assertEqual(len(cli.calls), 1)
        default = float(cli.words()[0][-1])
        self.assertTrue(
            30 <= default <= 40 - RUN.WAIT_FOR_SPARE_S, default
        )  # 300 s cut to what the run has left

    def test_a_timeout_longer_than_one_call_is_refused_at_once(self) -> None:
        reply, cli = self.run_guest(
            'try { d.wait({for: "quiet", timeout: 400}) } catch (e) { return [e.name, e.code, e.message] }'
        )
        self.assertEqual(
            cli.calls, []
        )  # a call cut at its 300 s budget would end the run (lab 7, 12-14)
        assert isinstance(reply, list)
        self.assertEqual(reply[:2], ["FrostlineError", "timeout"], reply)
        self.assertIn("at most 295 s", reply[2])

    def test_a_pinned_token_cannot_wait_for_another_run(self) -> None:
        token = {
            "scopes": ["drive"],
            "devices": ["d1"],
            "name": "pin",
            "hash": "d" * 64,
        }
        reply, cli = self.run_guest(
            'try { d.wait({for: ["run-done", "agent-1"]}) } catch (e) { return [e.name, e.code] }',
            token_policy=token,
        )
        self.assertEqual((reply, cli.calls), (["FrostlineError", "scope"], []))

    def test_only_an_unpinned_admin_waits_for_a_host_file(self) -> None:
        token = {"scopes": ["drive"], "devices": [], "name": "member", "hash": "e" * 64}
        reply, cli = self.run_guest(
            'try { d.wait({for: ["file", "/var/tmp/out/done.json"]}) } catch (e) { return [e.name, e.code] }',
            token_policy=token,
        )
        self.assertEqual((reply, cli.calls), (["FrostlineError", "scope"], []))


class WaitForDeclared(unittest.TestCase):
    def test_fl_d_ts_declares_the_conditions_the_core_knows(self) -> None:
        types = (TOOLS / "fl.d.ts").read_text(encoding="utf-8")
        self.assertIn(
            "type WaitCondition = " + " | ".join(f'"{c}"' for c in CONDITIONS) + ";",
            types,
        )
        self.assertIn(
            "| { for: WaitFor; hold?: number; timeout?: number }): FrostlineWait;",
            types,
        )
        core = (CANON / "go/domain/waitcond/waitcond.go").read_text(encoding="utf-8")
        listed = re.search(r"var Conditions = \[\]string\{([^}]*)\}", core)
        assert listed is not None
        self.assertEqual(
            json.loads("[" + listed.group(1) + "]"), [*CONDITIONS, "run-done", "file"]
        )
        self.assertNotIn(
            'alias(path, args, "for", "label")',
            (TOOLS / "prelude.js").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
