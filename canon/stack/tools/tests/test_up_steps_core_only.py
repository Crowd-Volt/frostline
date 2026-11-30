"""REVIEW-1787 B1 for `up`, `relaunch` and `down`: `_runtime` is the core's own entry point. Nobody can run it, whoever they are,
except that `boot.run` is also the runtime's own launches (children started with the gate variable), and what a request does is
bounded by the store and the caller it runs as, never by a word the caller chose.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_steps_core_only"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_users as USERS  # noqa: E402


def _cli(
    *argv: str, state: str, request: dict | None = None, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("SUDO_", "FROSTLINE_"))
    }
    env.update(FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state, **extra)
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / "frostline.py"), *argv],
        input=json.dumps(request) if request is not None else "",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def _ask(method: str, **spec: object) -> dict:
    return {"v": 1, "method": method, "spec": spec}


class NobodyRunsTheEntryPoint(unittest.TestCase):
    def test_a_member_may_not_type_it(self) -> None:
        with mock.patch.object(USERS, "is_admin", return_value=False):
            for step in ("_runtime", "_warm-app"):
                self.assertIsNotNone(USERS.hidden_check(step, "alice"), step)
                self.assertNotIn(step, USERS.MEMBER_HIDDEN)

    def test_the_cli_refuses_each_request_without_the_cores_marker(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv, request in (
                (["_runtime", "up"], _ask("boot.admit", words=["Demo"])),
                (["_runtime", "up"], _ask("boot.launch", words=["Demo"])),
                (
                    ["_runtime", "up"],
                    _ask("boot.settle", spec={}, token={}, running=True, transient={}),
                ),
                (["--device", "d1", "_runtime", "up"], _ask("boot.launch")),
                (["_runtime", "up"], _ask("boot.run", words=["Demo"])),
                (["_runtime", "relaunch"], _ask("boot.relaunch")),
                (
                    ["--device", "d1", "_runtime", "relaunch"],
                    _ask("boot.relaunch", clear_state=True),
                ),
                (["_runtime", "down"], _ask("stop.begin", timeout=240)),
                (
                    ["--device", "d1", "_runtime", "down"],
                    _ask("stop.finish", sid="x", started=1, finish_by=2, timeout=1),
                ),
                (["_runtime", "up"], None),
            ):
                with self.subTest(argv=argv, request=request):
                    out = _cli(*argv, state=state, request=request)
                    self.assertNotEqual(out.returncode, 0, out.stdout)
                    answer = json.loads(out.stdout.strip().splitlines()[-1])
                    self.assertEqual(
                        (answer["error"], answer["message"]),
                        ("usage", "unknown command _runtime"),
                    )
            out = _cli("_warm-app", "--app", "/etc", "--name", "x", state=state)
            self.assertIn("unknown command _warm-app", out.stdout)

    def test_the_gate_variable_opens_only_the_runtimes_own_launch(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv, request in (
                (["_runtime", "up"], _ask("boot.launch")),
                (
                    ["_runtime", "up"],
                    _ask("boot.settle", spec={}, token={}, running=True, transient={}),
                ),
                (["_runtime", "relaunch"], _ask("boot.relaunch")),
                (["_runtime", "down"], _ask("stop.begin", timeout=1)),
            ):
                out = _cli(*argv, state=state, request=request, FROSTLINE_GATED="alice")
                self.assertIn("unknown command _runtime", out.stdout, request["method"])
            out = _cli(
                "_warm-app",
                "--app",
                "/x.app",
                "--name",
                "x",
                state=state,
                FROSTLINE_GATED="alice",
            )
            self.assertIn("unknown command _warm-app", out.stdout)
            out = _cli(
                "_runtime",
                "up",
                state=state,
                request=_ask("boot.run", words=["--app", "/nonexistent.app"]),
                FROSTLINE_GATED="runtime",
            )
            self.assertNotIn(
                "unknown command _runtime", out.stdout + out.stderr
            )  # the runtime's own launch is let through

    def test_the_marker_opens_the_entry_point_past_the_check(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            out = _cli(
                "_runtime",
                "up",
                state=state,
                request=_ask("boot.bogus"),
                FROSTLINE_CORE_STEP="1",
            )
            answer = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertEqual(
                answer["message"], "the runtime has no request 'boot.bogus' of up"
            )  # it says what is wrong, not "unknown command"

    def test_a_request_is_judged_by_its_own_words_and_the_verb_it_serves(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv, request, why in (
                (
                    ["_runtime", "down"],
                    _ask("boot.launch"),
                    "the runtime has no request 'boot.launch' of down",
                ),
                (
                    ["_runtime", "up"],
                    _ask("stop.begin", timeout=1),
                    "the runtime has no request 'stop.begin' of up",
                ),
                (
                    ["_runtime", "relaunch"],
                    _ask("boot.launch"),
                    "the runtime has no request 'boot.launch' of relaunch",
                ),
                (
                    ["_runtime", "down"],
                    _ask(
                        "stop.finish",
                        sid="x",
                        started=1,
                        finish_by=2,
                        timeout=1,
                        record={},
                    ),
                    "stop.finish is not asked with those fields",
                ),
                (
                    ["_runtime", "down"],
                    _ask(
                        "stop.finish",
                        sid="x",
                        started=1,
                        finish_by=2,
                        timeout=1,
                        member="x",
                    ),
                    "stop.finish is not asked with those fields",
                ),
                (
                    ["_runtime", "up"],
                    _ask("boot.launch", nonsense=True),
                    "boot.launch is not asked with those values",
                ),
            ):
                with self.subTest(request=request):
                    out = _cli(
                        *argv, state=state, request=request, FROSTLINE_CORE_STEP="1"
                    )
                    answer = json.loads(out.stdout.strip().splitlines()[-1])
                    self.assertEqual(
                        (answer["error"], answer["message"]), ("usage", why), out.stdout
                    )
            out = _cli(
                "_runtime",
                "down",
                state=state,
                request={"v": 2, "method": "stop.end", "spec": {}},
                FROSTLINE_CORE_STEP="1",
            )
            self.assertIn("version 1 of its protocol", out.stdout)

    def test_a_solo_handed_to_a_launch_is_refused_as_a_fault_of_the_core(self) -> None:
        # REVIEW-1799b N1: the core names no whole-box session to a launch, so one that arrives is its bug and is said loudly
        marker, gate = {"FROSTLINE_CORE_STEP": "1"}, {"FROSTLINE_GATED": "runtime"}
        for argv, request, extra in (
            (["--solo", "_runtime", "up"], _ask("boot.admit"), marker),
            (["--solo", "_runtime", "up"], _ask("boot.launch", words=["x"]), marker),
            (["--solo", "_runtime", "up"], _ask("boot.run", words=["x"]), gate),
            (["--solo", "_runtime", "relaunch"], _ask("boot.relaunch"), marker),
            # a --device before it: the word after --device is its value, not the verb
            (
                ["--device", "d1", "--solo", "_runtime", "up"],
                _ask("boot.launch", words=["x"]),
                marker,
            ),
        ):
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as state:
                out = _cli(*argv, state=state, request=request, **extra)
                answer = json.loads(out.stdout.strip().splitlines()[-1])
                self.assertEqual(
                    (out.returncode, answer["cmd"], answer["error"]),
                    (22, "_runtime", "internal"),
                    out.stdout + out.stderr,
                )
                self.assertIn("--solo", answer["message"])
                self.assertEqual(
                    list(Path(state).rglob("*session*.json")),
                    [],
                    "a session was started",
                )


if __name__ == "__main__":
    unittest.main()
